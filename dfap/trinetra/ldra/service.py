"""Legal Data Request Agent service (program Module 10).

Gap analysis -> recommendations -> DRAFT request -> UNDER_REVIEW -> APPROVED (bound to the version hash)
-> ISSUED_MANUALLY (recorded, never performed here) -> RESPONSE_RECEIVED (imported through M02) -> CLOSED.

Safeguards:

* every action is case-authorized; review, approval, issue recording and response import need a human;
* separation of duties: the author, editors and submitter of a version cannot approve it (LDRM rule);
* approval requires a legally reviewed template with legal-basis text and the approver's authorization
  fields; TRINETRA writes no legal reference itself;
* there is no transmission code: issuance is recorded by a person with ``DISPATCH_REQUEST`` after doing it
  outside TRINETRA;
* responses are accepted only for an issued request whose approval is still bound to its current version,
  through a short-lived single-use admission grant derived from that approval, and are scope-checked;
* the lifecycle history is hash-chained and append-only (tamper-evident), alongside the audit journal.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.access import INGEST, READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import AuthorizationDenied, EvidenceIntegrityError, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.schema import IngestionOptions, canonical_json, sha256_text
from dfap.trinetra.ldra import analysis as A
from dfap.trinetra.ldra import documents as D
from dfap.trinetra.ldra.model import (
    APPROVED, APPROVED_STATES, CLOSED, DATASET_DOMAIN, DEFAULTS, DRAFT, ISSUED_MANUALLY, LDRA_VERSION, MANUAL_METHODS,
    REJECTED, RESPONSE_RECEIVED, STATUSES, TRANSITIONS, UNDER_REVIEW, uid,
)
from dfap.trinetra.ldra.templates import BUILTIN_ID, TemplateStore
from dfap.trinetra.ldra.validation import validate
from dfap.trinetra.log import get_logger

log = get_logger("trinetra.ldra")
GENESIS = "0" * 64
VIEW = "VIEW_REQUEST"
EDITABLE = {"purpose", "justification", "question", "targets", "supporting_evidence", "recipient", "template",
            "priority", "dataset_type"}
INTERPRETATION = ("Gaps, questions and recommendations describe evidence the case does not hold or that "
                  "conflicts; they are not findings about any person. Recommendations are drafts for authorized "
                  "human review: TRINETRA never sends a request, and an approval in TRINETRA is an internal "
                  "review record, not legal authority.")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _aware(value, field):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ValidationFailed(f"{field} must be an ISO-8601 time") from None
    if dt.tzinfo is None:
        raise ValidationFailed(f"{field} needs a time zone")
    return dt


def resolve_parameters(overrides):
    overrides = dict(overrides or {})
    unknown = set(overrides) - set(DEFAULTS)
    if unknown:
        raise ValidationFailed(f"Unknown LDRA parameters: {', '.join(sorted(unknown))}")
    p = {**DEFAULTS, **overrides}
    for k, v in p.items():
        if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
            raise ValidationFailed(f"{k} must be a positive integer")
    return p


class LDRAService:
    def __init__(self, engine, *, events=None, parameters=None, orchestrator=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events, self.orchestrator = events, orchestrator
        self.parameters = resolve_parameters(parameters)
        apply_migrations(self.repository)
        self.templates = TemplateStore(self.repository, self.guard, self.audit)
        # Short-lived, single-use admission grants derived from approved requests (response import only).
        self._grants, self._grant_lock = {}, threading.Lock()
        host_lookup = engine.grant_lookup

        def lookup(grant_id):
            with self._grant_lock:
                grant = self._grants.get(grant_id)
            return grant if grant is not None else (host_lookup(grant_id) if host_lookup else None)

        engine.grant_lookup = lookup

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ inputs
    def _records(self, case_id):
        with self.repository.lock:
            rows = self._db().execute("SELECT record, row_sha256 FROM trinetra_records WHERE case_id=? "
                                      "ORDER BY occurred_at, record_id", (case_id,)).fetchall()
            ev = self._db().execute("SELECT evidence_id, source_name, detected_domain, source_sha256 FROM "
                                    "trinetra_evidence WHERE case_id=?", (case_id,)).fetchall()
        records = []
        for r in rows:
            rec = json.loads(r["record"])
            if rec["provenance"]["row_sha256"] != r["row_sha256"]:
                raise EvidenceIntegrityError()
            records.append(rec)
        return records, {e["evidence_id"]: dict(e) for e in ev}

    def _latest(self, table, case_id):
        with self.repository.lock:
            row = self._db().execute(f"SELECT version, output, output_sha256 FROM {table} WHERE case_id=? "
                                     "ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
        if row is None:
            return None, None
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "run_version": row["version"]}, \
            {"version": row["version"], "output_sha256": row["output_sha256"]}

    def _brief_requests(self, case_id):
        out = []
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_ldra_requests WHERE case_id=?", (case_id,)).fetchall()
        for r in rows:
            content, _ = self._version(r["request_id"], r["current_version"])
            approved = self._approval(r["request_id"]) is not None
            out.append({"request_id": r["request_id"], "request_number": r["request_number"], "status": r["status"],
                        "dataset_type": content["dataset_type"], "targets": content["targets"], "approved": approved})
        return out

    # ------------------------------------------------------------------ gap analysis (M10.02-M10.03)
    def analyse(self, *, credential, case_id) -> dict:
        user = self.guard.require(credential, case_id, READ)
        return self.run_for(user, case_id)

    def run_for(self, user, case_id, *, workflow_id=None, should_stop=None) -> dict:
        self.guard.require_principal(user.user_id, case_id, READ)
        records, evidence = self._records(case_id)
        timeline, tl = self._latest("trinetra_timeline_runs", case_id)
        er, err = self._latest("trinetra_er_runs", case_id)
        fusion, fu = self._latest("trinetra_fusion_runs", case_id)
        anomaly, an = self._latest("trinetra_anomaly_runs", case_id)
        if anomaly is not None:
            with self.repository.lock:
                anomaly["_reviewed"] = {r["anomaly_id"] for r in self._db().execute(
                    "SELECT DISTINCT anomaly_id FROM trinetra_anomaly_reviews WHERE case_id=? AND decision != "
                    "'NEEDS_MORE_REVIEW'", (case_id,)).fetchall()}
        existing = self._brief_requests(case_id)
        if should_stop:
            should_stop()
        digest = sha256_text(canonical_json({
            "records": sha256_text("".join(r["provenance"]["row_sha256"] for r in records)),
            "timeline": tl, "er": err, "fusion": fu, "anomaly": an,
            "anomaly_reviews": sorted(anomaly["_reviewed"]) if anomaly else [],
            "requests": sorted((r["request_id"], r["status"]) for r in existing), "parameters": self.parameters,
            "ldra": LDRA_VERSION}))
        with self.repository.lock:
            latest = self._db().execute("SELECT * FROM trinetra_ldra_analyses WHERE case_id=? ORDER BY version DESC "
                                        "LIMIT 1", (case_id,)).fetchone()
        if latest and latest["input_digest"] == digest:
            return self._render_analysis(latest, unchanged=True)
        result = A.analyse(case_id, records=records, evidence=evidence, timeline=timeline, er=er, fusion=fusion,
                           anomaly=anomaly, existing_requests=existing, parameters=self.parameters)
        output = {**result, "case_id": case_id, "ldra_version": LDRA_VERSION, "parameters": self.parameters,
                  "inputs": {"records": len(records), "timeline": tl, "entity_resolution": err, "fusion": fu,
                             "anomaly": an, "existing_requests": len(existing)},
                  "interpretation": INTERPRETATION,
                  "limitations": ["Only gap kinds the analysis implements are found (timeline gaps and conflicts, "
                                  "unobserved counterpart accounts, contradictions, open review items).",
                                  "Recommendations name no recipient; a person chooses the provider.",
                                  "Redundancy is checked against TRINETRA requests and case records only."]
                  + ([] if timeline else ["No timeline run: timeline gaps and conflicts are not analysed."])}
        body = canonical_json(output)
        with self.repository.transaction():
            row = self._db().execute("SELECT MAX(version) v FROM trinetra_ldra_analyses WHERE case_id=?",
                                     (case_id,)).fetchone()
            version = (row["v"] or 0) + 1
            self._db().execute("INSERT INTO trinetra_ldra_analyses VALUES (?,?,?,?,?,?,?,?)",
                               (case_id, version, _now(), user.user_id, LDRA_VERSION, digest, body, sha256_text(body)))
        self.audit.log_event("LDRA_GAP_ANALYSIS_CREATED", "TRINETRALDRA", case_id, user.user_id,
                             {"version": version, "output_sha256": sha256_text(body), **result["summary"]})
        if workflow_id is None:
            self._emit("EVIDENCE_GAP_IDENTIFIED", case_id, {"gap_analysis_version": version,
                                                            "gaps": result["summary"]["gaps"],
                                                            "recommendations": result["summary"]["recommendations"]},
                       f"ldra-gaps:{version}")
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_ldra_analyses WHERE case_id=? AND version=?",
                                     (case_id, version)).fetchone()
        return self._render_analysis(row)

    @staticmethod
    def _render_analysis(row, unchanged=False):
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        out = json.loads(row["output"])
        return {"version": row["version"], "created_at": row["created_at"], "created_by": row["created_by"],
                "output_sha256": row["output_sha256"], "unchanged": unchanged, "summary": out["summary"],
                "interpretation": out["interpretation"], "limitations": out["limitations"]}

    def analysis_internal(self, case_id, version=None) -> dict:
        q, args = "SELECT * FROM trinetra_ldra_analyses WHERE case_id=?", [case_id]
        if version is not None:
            q, args = q + " AND version=?", args + [version]
        with self.repository.lock:
            row = self._db().execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()
        if row is None:
            raise NotFound("No gap analysis for this case")
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "version": row["version"]}

    def section(self, *, credential, case_id, name, version=None, status=None, offset=0, limit=200) -> dict:
        self.guard.require(credential, case_id, VIEW)
        if name not in {"gaps", "questions", "recommendations"}:
            raise NotFound("Unknown section")
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")
        out = self.analysis_internal(case_id, version)
        items = out[name]
        if status:
            items = [i for i in items if i.get("status") == status]
        return {"version": out["version"], "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit], "interpretation": out["interpretation"]}

    def analyses(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_ldra_analyses WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        return [self._render_analysis(r) for r in rows]

    # ------------------------------------------------------------------ request storage
    def _row(self, case_id, request_id):
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_ldra_requests WHERE request_id=? AND case_id=?",
                                     (request_id, case_id)).fetchone()
        if row is None:
            raise NotFound("Request not found in this case")
        return dict(row)

    def _version(self, request_id, version):
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_ldra_request_versions WHERE request_id=? AND version=?",
                                     (request_id, version)).fetchone()
        if row is None:
            raise NotFound("Request version not found")
        if sha256_text(row["content"]) != row["content_sha256"]:
            raise EvidenceIntegrityError()
        return json.loads(row["content"]), row["content_sha256"]

    def _approval(self, request_id):
        """The approval in force: bound to the request's current version and its content hash."""
        with self.repository.lock:
            req = self._db().execute("SELECT status, current_version FROM trinetra_ldra_requests WHERE request_id=?",
                                     (request_id,)).fetchone()
            row = self._db().execute("SELECT * FROM trinetra_ldra_approvals WHERE request_id=? ORDER BY at DESC, "
                                     "approval_id DESC LIMIT 1", (request_id,)).fetchone()
        if req is None or row is None or req["status"] not in APPROVED_STATES:
            return None
        _, digest = self._version(request_id, req["current_version"])
        if row["request_version"] != req["current_version"] or row["content_sha256"] != digest:
            return None
        return {**dict(row), "authorization": json.loads(row["auth_fields"]), **json.loads(row["auth_fields"])}

    def _history_rows(self, request_id):
        with self.repository.lock:
            return [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_ldra_history WHERE request_id=? ORDER BY seq", (request_id,)).fetchall()]

    @staticmethod
    def _entry_hash(prev, entry):
        return hashlib.sha256((prev + canonical_json(entry)).encode()).hexdigest()

    def _append_history(self, request, actor, action, to_status, version, payload):
        """Inside a transaction."""
        last = self._db().execute("SELECT seq, entry_hash FROM trinetra_ldra_history WHERE request_id=? ORDER BY seq "
                                  "DESC LIMIT 1", (request["request_id"],)).fetchone()
        seq, prev = (last["seq"] + 1, last["entry_hash"]) if last else (1, GENESIS)
        entry = {"request_id": request["request_id"], "seq": seq, "case_id": request["case_id"], "at": _now(),
                 "actor": actor, "action": action, "from_status": request.get("status"), "to_status": to_status,
                 "request_version": version, "payload": payload}
        h = self._entry_hash(prev, entry)
        self._db().execute("INSERT INTO trinetra_ldra_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (entry["request_id"], seq, entry["case_id"], entry["at"], actor, action, entry["from_status"],
                            to_status, version, canonical_json(payload), prev, h))
        return seq

    def verify_history(self, request_id) -> dict:
        prev = GENESIS
        rows = self._history_rows(request_id)
        for r in rows:
            entry = {"request_id": r["request_id"], "seq": r["seq"], "case_id": r["case_id"], "at": r["at"],
                     "actor": r["actor"], "action": r["action"], "from_status": r["from_status"],
                     "to_status": r["to_status"], "request_version": r["request_version"],
                     "payload": json.loads(r["payload"])}
            if r["prev_hash"] != prev or self._entry_hash(prev, entry) != r["entry_hash"]:
                return {"valid": False, "entries": len(rows), "broken_at_seq": r["seq"]}
            prev = r["entry_hash"]
        return {"valid": True, "entries": len(rows), "head": prev}

    def _transition(self, request, to_status, actor, action, payload, *, version=None, insert=None):
        """Validate, persist and announce one lifecycle step (one transaction)."""
        frm = request["status"]
        if frm is not None and frm != to_status and to_status not in TRANSITIONS[frm]:
            raise SourceConflict(f"A request in {frm} cannot move to {to_status}")
        version = version or request["current_version"]
        with self.repository.transaction():
            current = self._db().execute("SELECT status, current_version FROM trinetra_ldra_requests WHERE "
                                         "request_id=?", (request["request_id"],)).fetchone()
            if frm is not None and (current is None or current["status"] != frm
                                    or current["current_version"] != request["current_version"]):
                raise SourceConflict("The request changed; reload it")
            if insert:
                insert()
            if frm is None:
                self._db().execute("INSERT INTO trinetra_ldra_requests VALUES (?,?,?,?,?,?,?,?)",
                                   (request["request_id"], request["case_id"], request["request_number"], _now(),
                                    actor, to_status, version, _now()))
            else:
                self._db().execute("UPDATE trinetra_ldra_requests SET status=?, current_version=?, updated_at=? "
                                   "WHERE request_id=?", (to_status, version, _now(), request["request_id"]))
            seq = self._append_history(request, actor, action, to_status, version, payload)
        self.audit.log_event(f"LDRA_{action}", "TRINETRALDRARequest", request["request_id"], actor,
                             {"case_id": request["case_id"], "from": frm, "to": to_status, "version": version})
        if frm != to_status:
            self._emit("LEGAL_REQUEST_STATUS_CHANGED", request["case_id"],
                       {"request_id": request["request_id"], "request_number": request["request_number"],
                        "from_status": frm, "to_status": to_status, "request_version": version},
                       f"ldra:{request['request_id']}:{seq}")

    def _emit(self, kind, case_id, payload, dedup):
        if self.events is None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType(kind), case_id=case_id, source_agent="A07-LEGAL-DATA-REQUEST",
                                      correlation_id=dedup[:128], payload=payload, dedup_key=dedup[:256]))
        except Exception:
            log.warning("ldra event rejected")

    def _insert_version(self, request_id, version, actor, content):
        body = canonical_json(content)
        self._db().execute("INSERT INTO trinetra_ldra_request_versions VALUES (?,?,?,?,?,?)",
                           (request_id, version, _now(), actor, body, sha256_text(body)))
        return sha256_text(body)

    # ------------------------------------------------------------------ drafting (M10.03-M10.05)
    def _template_ref(self, template_id=None, version=None):
        t = self.templates.get(template_id or BUILTIN_ID, version)
        return {"template_id": t["template_id"], "version": t["version"]}

    def _from_recommendations(self, case_id, recommendation_ids, analysis_version=None):
        out = self.analysis_internal(case_id, analysis_version)
        by_id = {r["recommendation_id"]: r for r in out["recommendations"]}
        recs = []
        for rid in recommendation_ids:
            rec = by_id.get(rid)
            if rec is None:
                raise NotFound(f"Recommendation {rid} is not in gap analysis v{out['version']}")
            if rec["status"] in {"REDUNDANT", "UNSUPPORTED"}:
                raise ValidationFailed(f"Recommendation {rid} is {rec['status']}: "
                                       + "; ".join(i["message"] for i in rec["issues"] if i["severity"] == "ERROR"))
            recs.append(rec)
        if not recs or len(recs) > 10 or len({r["dataset_type"] for r in recs}) != 1:
            raise ValidationFailed("Combine 1-10 recommendations of one dataset type in a request")
        first = recs[0]
        refs = []
        for r in recs:
            refs += [x for x in r["supporting_evidence"] if x not in refs]
        return {
            "objective": first["objective"], "question": first["question"],
            "purpose": first["objective_text"] + ". " + first["question"],
            "justification": " ".join(dict.fromkeys(r["justification"] for r in recs)),
            "dataset_type": first["dataset_type"],
            "targets": [{**r["target"], "start_time": r["start_time"], "end_time": r["end_time"],
                         "requested_categories": list(r["requested_categories"]),
                         "justification": r["justification"][:1000]} for r in recs],
            "supporting_evidence": refs[:50],
            "recommended_scope": {f"{r['target']['target_type']}:{r['target']['target_value']}":
                                  {"start_time": r["start_time"], "end_time": r["end_time"],
                                   "requested_categories": r["requested_categories"]} for r in recs},
            "recommendation_ids": [r["recommendation_id"] for r in recs],
            "gap_ids": sorted({g for r in recs for g in r["gap_ids"]}),
            "gap_analysis_version": out["version"],
        }

    @staticmethod
    def _manual(content):
        if not isinstance(content, dict) or set(content) - EDITABLE - {"objective"}:
            raise ValidationFailed(f"Request content may contain only: {sorted(EDITABLE | {'objective'})}")
        for key in ("purpose", "justification", "dataset_type", "targets", "supporting_evidence"):
            if key not in content:
                raise ValidationFailed(f"{key} is required")
        return {"objective": content.get("objective"), "question": content.get("question"), **content,
                "recommended_scope": {}, "recommendation_ids": [], "gap_ids": []}

    def create_request(self, *, credential, case_id, recommendation_ids=None, content=None, template_id=None,
                       template_version=None, analysis_version=None) -> dict:
        user = self.guard.require_human(credential, case_id, "CREATE_REQUEST")
        return self.create_for(user, case_id, recommendation_ids=recommendation_ids, content=content,
                               template_id=template_id, template_version=template_version,
                               analysis_version=analysis_version)

    def create_for(self, user, case_id, *, recommendation_ids=None, content=None, template_id=None,
                   template_version=None, analysis_version=None, workflow_id=None) -> dict:
        self.guard.require_principal(user.user_id, case_id, "CREATE_REQUEST")
        if bool(recommendation_ids) == bool(content):
            raise ValidationFailed("Give either recommendation_ids or content")
        body = (self._from_recommendations(case_id, recommendation_ids, analysis_version) if recommendation_ids
                else self._manual(content))
        body.setdefault("recipient", {"name": None, "provider_id": None, "address": None, "contact": None})
        body.setdefault("priority", "ROUTINE")
        body["template"] = self._template_ref(template_id or (content or {}).get("template", {}).get("template_id"),
                                              template_version or (content or {}).get("template", {}).get("version"))
        body["case_id"] = case_id
        request_id = f"LDQ-{uuid.uuid4().hex[:20].upper()}"
        number = f"TRN-LDR-{datetime.now(timezone.utc).year}-{uuid.uuid4().hex[:10].upper()}"
        request = {"request_id": request_id, "case_id": case_id, "request_number": number, "status": None,
                   "current_version": 1}
        self._transition(request, DRAFT, user.user_id, "REQUEST_CREATED",
                         {"recommendation_ids": body["recommendation_ids"], "workflow_id": workflow_id,
                          "template": body["template"]}, version=1,
                         insert=lambda: self._insert_version(request_id, 1, user.user_id, body))
        return self._describe(case_id, request_id)

    def update_request(self, *, credential, case_id, request_id, changes, expected_version) -> dict:
        user = self.guard.require_human(credential, case_id, "EDIT_DRAFT")
        req = self._row(case_id, request_id)
        if req["status"] != DRAFT:
            raise SourceConflict("Only a DRAFT can be edited; request a revision to return it to DRAFT")
        if expected_version != req["current_version"]:
            raise SourceConflict("The request changed; reload it before editing")
        if not isinstance(changes, dict) or not changes or set(changes) - EDITABLE:
            raise ValidationFailed(f"Editable fields: {sorted(EDITABLE)}")
        content, _ = self._version(request_id, req["current_version"])
        new = {**content, **changes}
        if "template" in changes:
            t = changes["template"] or {}
            new["template"] = self._template_ref(t.get("template_id"), t.get("version"))
        version = req["current_version"] + 1
        self._transition(req, DRAFT, user.user_id, "REQUEST_EDITED", {"fields": sorted(changes)}, version=version,
                         insert=lambda: self._insert_version(request_id, version, user.user_id, new))
        return self._describe(case_id, request_id)

    # ------------------------------------------------------------------ reads
    def _validation(self, case_id, content, stage, request_id=None, authorization=None):
        records, evidence = self._records(case_id)
        try:
            template = self.templates.get(content["template"]["template_id"], content["template"]["version"])
        except (NotFound, KeyError, TypeError):
            template = None
        return validate(content, stage=stage, index=A.RecordIndex(records, evidence), template=template,
                        parameters=self.parameters, authorization=authorization,
                        other_requests=self._brief_requests(case_id), request_id=request_id)

    def _allowed(self, status):
        return sorted(TRANSITIONS[status])

    def _describe(self, case_id, request_id) -> dict:
        req = self._row(case_id, request_id)
        content, digest = self._version(request_id, req["current_version"])
        approval = self._approval(request_id)
        issue = self._issue(request_id)
        with self.repository.lock:
            responses = self._db().execute("SELECT COUNT(*) n FROM trinetra_ldra_responses WHERE request_id=?",
                                           (request_id,)).fetchone()["n"]
        return {**req, "content": content, "content_sha256": digest,
                "approval": {k: approval[k] for k in ("approval_id", "request_version", "content_sha256", "at",
                                                      "approver", "approver_role", "authorization")} if approval else None,
                "manual_issue": issue, "responses": responses, "next_statuses": self._allowed(req["status"]),
                "validation": self._validation(case_id, content, "submit" if req["status"] == DRAFT else "draft",
                                               request_id)}

    def _issue(self, request_id):
        for h in reversed(self._history_rows(request_id)):
            if h["action"] == "ISSUED_MANUALLY":
                return {**json.loads(h["payload"]), "recorded_by": h["actor"], "recorded_at": h["at"]}
        return None

    def get(self, *, credential, case_id, request_id) -> dict:
        self.guard.require(credential, case_id, VIEW)
        return self._describe(case_id, request_id)

    def list(self, *, credential, case_id, status=None) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        if status and status not in STATUSES:
            raise ValidationFailed(f"status must be one of {list(STATUSES)}")
        q, args = "SELECT * FROM trinetra_ldra_requests WHERE case_id=?", [case_id]
        if status:
            q, args = q + " AND status=?", args + [status]
        with self.repository.lock:
            rows = self._db().execute(q + " ORDER BY created_at, request_id", args).fetchall()
        out = []
        for r in rows:
            content, digest = self._version(r["request_id"], r["current_version"])
            out.append({**dict(r), "dataset_type": content["dataset_type"], "objective": content.get("objective"),
                        "targets": len(content["targets"]), "content_sha256": digest})
        return out

    def versions(self, *, credential, case_id, request_id) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        self._row(case_id, request_id)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_ldra_request_versions WHERE request_id=? ORDER BY "
                                      "version", (request_id,)).fetchall()
        return [{"version": r["version"], "created_at": r["created_at"], "created_by": r["created_by"],
                 "content_sha256": r["content_sha256"], "content": json.loads(r["content"])} for r in rows]

    def validate_request(self, *, credential, case_id, request_id, stage="submit", authorization=None) -> dict:
        self.guard.require(credential, case_id, VIEW)
        if stage not in {"draft", "submit", "approve"}:
            raise ValidationFailed("stage must be draft, submit or approve")
        req = self._row(case_id, request_id)
        content, _ = self._version(request_id, req["current_version"])
        return self._validation(case_id, content, stage, request_id, authorization)

    def history(self, *, credential, case_id, request_id) -> dict:
        self.guard.require(credential, case_id, VIEW)
        self._row(case_id, request_id)
        rows = self._history_rows(request_id)
        return {"entries": [{**{k: r[k] for k in r if k != "payload"}, "payload": json.loads(r["payload"])}
                            for r in rows], "chain": self.verify_history(request_id)}

    def comments(self, *, credential, case_id, request_id) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        self._row(case_id, request_id)
        with self.repository.lock:
            return [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_ldra_comments WHERE request_id=? ORDER BY at, comment_id", (request_id,))]

    def responses(self, *, credential, case_id, request_id) -> list[dict]:
        self.guard.require(credential, case_id, VIEW)
        self._row(case_id, request_id)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_ldra_responses WHERE request_id=? ORDER BY imported_at",
                                      (request_id,)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    # ------------------------------------------------------------------ review (M10.06-M10.07)
    def _comment_row(self, req, user_id, kind, text):
        cid = f"LCM-{uuid.uuid4().hex[:20].upper()}"
        self._db().execute("INSERT INTO trinetra_ldra_comments VALUES (?,?,?,?,?,?,?,?)",
                           (cid, req["request_id"], req["case_id"], _now(), user_id, kind, req["current_version"], text))

    def add_comment(self, *, credential, case_id, request_id, text) -> list[dict]:
        user = self.guard.require_human(credential, case_id, VIEW)
        req = self._row(case_id, request_id)
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
            raise ValidationFailed("A comment needs 1-4000 characters")
        self._comment_only(req, user.user_id, text.strip())
        return self.comments(credential=credential, case_id=case_id, request_id=request_id)

    def _comment_only(self, req, user_id, text):
        with self.repository.transaction():
            self._comment_row(req, user_id, "COMMENT", text)
            self._append_history(req, user_id, "COMMENT_ADDED", req["status"], req["current_version"],
                                 {"length": len(text)})
        self.audit.log_event("LDRA_COMMENT_ADDED", "TRINETRALDRARequest", req["request_id"], user_id,
                             {"case_id": req["case_id"]})

    def submit(self, *, credential, case_id, request_id, note="") -> dict:
        user = self.guard.require_human(credential, case_id, "SUBMIT_REQUEST")
        req = self._row(case_id, request_id)
        if req["status"] != DRAFT:
            raise SourceConflict(f"A request in {req['status']} cannot be submitted")
        content, digest = self._version(request_id, req["current_version"])
        result = self._validation(case_id, content, "submit", request_id)
        if not result["valid"]:
            raise ValidationFailed("Request is not ready for review: " + "; ".join(
                f"{i['code']} ({i['field']})" for i in result["issues"] if i["severity"] == "ERROR"))
        self._transition(req, UNDER_REVIEW, user.user_id, "SUBMITTED_FOR_REVIEW",
                         {"content_sha256": digest, "warnings": [i["code"] for i in result["issues"]], "note": note})
        return self._describe(case_id, request_id)

    def _version_actors(self, request_id, version):
        """Everyone who authored, edited or submitted the version under review (separation of duties)."""
        actors = set()
        for h in self._history_rows(request_id):
            if h["action"] in {"REQUEST_CREATED", "REQUEST_EDITED", "SUBMITTED_FOR_REVIEW"}:
                actors.add(h["actor"])
        return actors

    def review(self, *, credential, case_id, request_id, decision, comment, authorization=None,
               expected_version=None) -> dict:
        if decision not in {"APPROVE", "REJECT", "REQUEST_REVISION"}:
            raise ValidationFailed("decision must be APPROVE, REJECT or REQUEST_REVISION")
        permission = "AUTHORIZE_REQUEST" if decision == "APPROVE" else "REVIEW_LEGAL"
        try:
            user = self.guard.require_human(credential, case_id, permission)
        except AuthorizationDenied:
            if decision == "APPROVE":
                raise
            user = self.guard.require_human(credential, case_id, "AUTHORIZE_REQUEST")
        if not getattr(user, "designated_approver", False):
            raise AuthorizationDenied("Review decisions require a designated human reviewer")
        req = self._row(case_id, request_id)
        if req["status"] != UNDER_REVIEW:
            raise SourceConflict(f"A request in {req['status']} is not under review")
        if expected_version is not None and expected_version != req["current_version"]:
            raise SourceConflict("The request changed; reload it before deciding")
        if not isinstance(comment, str) or len(comment.strip()) < 10:
            raise ValidationFailed("A review decision needs a comment of at least 10 characters")
        if user.user_id in self._version_actors(request_id, req["current_version"]):
            self.audit.log_security_violation("LDRA_SEPARATION_OF_DUTIES", user.user_id,
                                              {"case_id": case_id, "target_id": request_id})
            raise AuthorizationDenied("Separation of duties: the author, editors and submitter cannot review "
                                      "their own request")
        content, digest = self._version(request_id, req["current_version"])
        if decision == "APPROVE":
            auth = {k: (authorization or {}).get(k) for k in ("authority_type", "authority_reference",
                                                               "issuing_authority", "valid_until", "note")}
            result = self._validation(case_id, content, "approve", request_id, auth)
            if not result["valid"]:
                raise ValidationFailed("Request cannot be approved: " + "; ".join(
                    f"{i['code']} ({i['field']})" for i in result["issues"] if i["severity"] == "ERROR"))
            approval_id = uid("LAP", request_id, req["current_version"], user.user_id, _now())

            def insert():
                self._db().execute("INSERT INTO trinetra_ldra_approvals VALUES (?,?,?,?,?,?,?,?)",
                                   (approval_id, request_id, req["current_version"], digest, _now(), user.user_id,
                                    user.role, canonical_json(auth)))
                self._comment_row(req, user.user_id, "APPROVAL", comment.strip())
            self._transition(req, APPROVED, user.user_id, "APPROVED",
                             {"approval_id": approval_id, "content_sha256": digest, "authorization": auth},
                             insert=insert)
        else:
            kind, target = ("REJECTION", REJECTED) if decision == "REJECT" else ("REVISION_REQUEST", DRAFT)
            self._transition(req, target, user.user_id, "REJECTED" if decision == "REJECT" else "REVISION_REQUESTED",
                             {"comment_kind": kind},
                             insert=lambda: self._comment_row(req, user.user_id, kind, comment.strip()))
        return self._describe(case_id, request_id)

    # ------------------------------------------------------------------ manual issue and responses (M10.09)
    def record_manual_issue(self, *, credential, case_id, request_id, method, issued_at, external_reference,
                            note="") -> dict:
        user = self.guard.require_human(credential, case_id, "DISPATCH_REQUEST")
        req = self._row(case_id, request_id)
        if req["status"] != APPROVED:
            raise SourceConflict("Only an APPROVED request can be recorded as issued")
        approval = self._approval(request_id)
        if approval is None:
            raise SourceConflict("The approval is not bound to the current version")
        if method not in MANUAL_METHODS:
            raise ValidationFailed(f"method must be one of {sorted(MANUAL_METHODS)}")
        when = _aware(issued_at, "issued_at")
        if when > datetime.now(timezone.utc) + timedelta(minutes=5) or when < _aware(approval["at"], "approved_at") \
                - timedelta(minutes=5):
            raise ValidationFailed("issued_at must be after the approval and not in the future")
        if not isinstance(external_reference, str) or not external_reference.strip():
            raise ValidationFailed("external_reference (the issuing office's reference) is required")
        self._transition(req, ISSUED_MANUALLY, user.user_id, "ISSUED_MANUALLY",
                         {"method": method, "issued_at": when.isoformat(), "external_reference": external_reference.strip(),
                          "note": note, "approval_id": approval["approval_id"],
                          "statement": "Issued outside TRINETRA by an authorized person; TRINETRA sent nothing."})
        return self._describe(case_id, request_id)

    def _scope_check(self, case_id, evidence_id, content):
        with self.repository.lock:
            rows = self._db().execute("SELECT record FROM trinetra_records WHERE case_id=? AND evidence_id=?",
                                      (case_id, evidence_id)).fetchall()
        windows = [(t["target_value"], A.parse(t["start_time"]), A.parse(t["end_time"])) for t in content["targets"]]
        counts = {"records": 0, "in_scope": 0, "outside_targets": 0, "outside_period": 0}
        for r in rows:
            rec = json.loads(r["record"])
            counts["records"] += 1
            values = {i["value"] for i in rec.get("identifiers", [])}
            matched = [w for w in windows if w[0] in values]
            when = A.parse(rec["occurred_at"])
            if not matched:
                counts["outside_targets"] += 1
            elif not any(s <= when < e for _, s, e in matched):
                counts["outside_period"] += 1
            else:
                counts["in_scope"] += 1
        out_of_scope = counts["outside_targets"] + counts["outside_period"]
        return {**counts, "out_of_scope": out_of_scope,
                "statement": ("All received records are within the approved scope." if not out_of_scope else
                              f"{out_of_scope} received record(s) fall outside the approved targets or period. They "
                              f"are preserved unchanged and flagged; decide whether they may be used.")}

    def import_response(self, *, credential, case_id, request_id, source_name, raw, received_at=None,
                        provider_reference="", source_timezone=None, trigger_analysis=True) -> dict:
        user = self.guard.require_human(credential, case_id, INGEST)
        self.guard.require_human(credential, case_id, "RECEIVE_RESPONSE")
        req = self._row(case_id, request_id)
        if req["status"] not in {ISSUED_MANUALLY, RESPONSE_RECEIVED}:
            raise SourceConflict("Responses are accepted only for a request recorded as issued")
        approval = self._approval(request_id)
        if approval is None:
            raise SourceConflict("The approval is not bound to the current version; the response is not accepted")
        if received_at is not None:
            _aware(received_at, "received_at")
        content, _ = self._version(request_id, req["current_version"])
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise ValidationFailed("The response file is empty")
        raw = bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        response_id = f"LRS-{uuid.uuid4().hex[:20].upper()}"
        domain = DATASET_DOMAIN[content["dataset_type"]]
        from dfap.trinetra.ingestion import AdmissionGrant
        grant_id = f"LDRA-GRANT-{response_id}"
        grant = AdmissionGrant(grant_id=grant_id, case_id=case_id, source_name=source_name, source_sha256=digest,
                               source_domain=domain, evidence_basis="AUTHORISED",
                               authority_reference=f"{approval['authority_reference']} / {req['request_number']}",
                               approved_by=approval["approver"],
                               expires_at=datetime.now(timezone.utc) + timedelta(minutes=10))
        with self._grant_lock:
            self._grants[grant_id] = grant
        try:
            job = self.engine.submit(credential=credential, case_id=case_id, source_name=source_name, raw=raw,
                                     grant_id=grant_id, wait=True,
                                     options=IngestionOptions(declared_domain=domain, source_timezone=source_timezone))
        finally:
            with self._grant_lock:
                self._grants.pop(grant_id, None)   # single use
        accepted = str(job.get("status", "")).startswith("COMPLETED")
        scope = self._scope_check(case_id, job["evidence_id"], content) if accepted else None
        workflow = None
        if accepted and trigger_analysis and self.orchestrator is not None:
            try:
                workflow = self.orchestrator.create_workflow(credential=credential, request={
                    "case_id": case_id, "workflow": "INCREMENTAL_EVIDENCE_ANALYSIS",
                    "objective": f"Incremental analysis of the response to {req['request_number']}",
                    "parameters": {"evidence_ids": [job["evidence_id"]]}})["workflow_id"]
            except Exception as exc:  # recorded, never hidden
                workflow = f"NOT_STARTED: {type(exc).__name__}"
        detail = {"received_at": received_at, "provider_reference": provider_reference, "job": job, "scope": scope,
                  "incremental_workflow_id": workflow, "approval_id": approval["approval_id"]}

        def insert():
            self._db().execute("INSERT INTO trinetra_ldra_responses VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               (response_id, request_id, case_id, _now(), user.user_id, source_name, digest,
                                job["evidence_id"], job.get("job_id"), str(job.get("status")), canonical_json(detail)))
        target = RESPONSE_RECEIVED if accepted else req["status"]
        if accepted:
            self._transition(req, target, user.user_id, "RESPONSE_IMPORTED",
                             {"response_id": response_id, "evidence_id": job["evidence_id"], "source_sha256": digest,
                              "scope": scope, "incremental_workflow_id": workflow}, insert=insert)
            self._emit("ADDITIONAL_EVIDENCE_RECEIVED", case_id, {"evidence_ids": [job["evidence_id"]]},
                       f"ldra-response:{response_id}")
        else:
            with self.repository.transaction():
                insert()
                self._append_history(req, user.user_id, "RESPONSE_NOT_ACCEPTED", req["status"], req["current_version"],
                                     {"response_id": response_id, "ingestion_status": job.get("status")})
        return {"response_id": response_id, "accepted": accepted, "evidence_id": job["evidence_id"],
                "ingestion": job, "scope": scope, "incremental_workflow_id": workflow,
                "request": self._describe(case_id, request_id)}

    def close(self, *, credential, case_id, request_id, reason) -> dict:
        user = self.guard.require_human(credential, case_id, "CLOSE_REQUEST")
        req = self._row(case_id, request_id)
        if not isinstance(reason, str) or len(reason.strip()) < 10:
            raise ValidationFailed("A closing reason of at least 10 characters is required")
        self._transition(req, CLOSED, user.user_id, "CLOSED", {"reason": reason.strip()})
        return self._describe(case_id, request_id)

    # ------------------------------------------------------------------ export (M10.08)
    def document(self, case_id, request_id, version=None) -> dict:
        req = self._row(case_id, request_id)
        v = version or req["current_version"]
        content, digest = self._version(request_id, v)
        t = content["template"]
        try:
            template = self.templates.get(t["template_id"], t["version"])
        except NotFound:
            raise SourceConflict("The request's template version is missing") from None
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_ldra_approvals WHERE request_id=? AND request_version=? "
                                     "ORDER BY at DESC LIMIT 1", (request_id, v)).fetchone()
        approval = None
        if row is not None and req["status"] in APPROVED_STATES:
            approval = {**dict(row), **json.loads(row["auth_fields"])}
        case = self.guard.cases.get_case(case_id) if hasattr(self.guard.cases, "get_case") else None
        case_info = {"case_number": getattr(case, "case_number", None), "title": getattr(case, "title", None)}
        return D.build(request=req, content=content, version=v, content_sha256=digest, template=template,
                       approval=approval, issue=self._issue(request_id), history=self._history_rows(request_id),
                       case=case_info)

    def export(self, *, credential, case_id, request_id, fmt="json", version=None) -> dict:
        user = self.guard.require(credential, case_id, VIEW)
        if fmt not in D.EXPORTERS:
            raise ValidationFailed(f"format must be one of {sorted(D.EXPORTERS)}")
        doc = self.document(case_id, request_id, version)
        writer, media = D.EXPORTERS[fmt]
        data = writer(doc)
        sha = hashlib.sha256(data).hexdigest()
        self.audit.log_event("LDRA_DOCUMENT_EXPORTED", "TRINETRALDRARequest", request_id, user.user_id,
                             {"case_id": case_id, "format": fmt, "version": doc["request"]["version"],
                              "state": doc["state"], "document_sha256": doc["document_sha256"], "file_sha256": sha})
        return {"content": data, "media_type": media, "format": fmt, "state": doc["state"],
                "version": doc["request"]["version"], "document_sha256": doc["document_sha256"], "sha256": sha,
                "filename": f"{doc['request']['request_number']}-v{doc['request']['version']}-{doc['state'].lower()}.{fmt}"}
