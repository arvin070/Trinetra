"""Request templates (program Module 10, M10.04).

Templates are versioned and immutable: an update is a new version. Administrators create and update them;
a separate human legal reviewer marks a specific version LEGALLY_REVIEWED (or RETIRED). TRINETRA supplies no
legal wording of its own: the only legal basis a document can carry is the text an administrator entered in a
template version that a legal reviewer then reviewed. The built-in template has none, so a request drafted on
it cannot be approved until a reviewed, jurisdiction-specific template is chosen.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.ldra.model import CATEGORIES

BUILTIN_ID = "GENERIC-UNREVIEWED"
PLACEHOLDERS = {"case_reference", "request_number", "request_version", "dataset_type", "recipient_name",
                "period_start", "period_end"}
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
TEMPLATE_ID = re.compile(r"[A-Z0-9][A-Z0-9_-]{2,63}\Z")
DECISIONS = {"LEGALLY_REVIEWED", "RETIRED"}

BUILTIN = {
    "title": "Generic evidence request (not legally reviewed)", "jurisdiction": "UNSPECIFIED",
    "dataset_types": sorted(CATEGORIES), "language": "en",
    "sections": [
        {"key": "request", "heading": "Request",
         "body": "The records described in the scope section are requested for case {case_reference} "
                 "(request {request_number}, version {request_version})."},
        {"key": "handling", "heading": "Handling",
         "body": "Please provide only the records within the stated scope and period, with a description of their "
                 "format and time zone."}],
    "legal_basis": None,
    "notes": "Built-in structural template. It contains no legal basis and is not legally reviewed; requests on it "
             "cannot be approved. Administrators add jurisdiction-specific templates for legal review.",
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def validate_content(content) -> dict:
    if not isinstance(content, dict):
        raise ValidationFailed("Template content must be an object")
    allowed = {"title", "jurisdiction", "dataset_types", "language", "sections", "legal_basis", "notes"}
    unknown = set(content) - allowed
    if unknown:
        raise ValidationFailed(f"Unknown template fields: {', '.join(sorted(unknown))}")
    for key in ("title", "jurisdiction"):
        if not isinstance(content.get(key), str) or not content[key].strip() or len(content[key]) > 200:
            raise ValidationFailed(f"{key} is required (1-200 characters)")
    ds = content.get("dataset_types")
    if not isinstance(ds, list) or not ds or not set(ds) <= set(CATEGORIES):
        raise ValidationFailed(f"dataset_types must be a non-empty subset of {sorted(CATEGORIES)}")
    sections = content.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 30:
        raise ValidationFailed("sections must be a list of 1-30 sections")
    for s in sections:
        if not isinstance(s, dict) or set(s) != {"key", "heading", "body"} or \
                not all(isinstance(s[k], str) and s[k].strip() for k in s):
            raise ValidationFailed("Each section needs key, heading and body text")
        if len(s["body"]) > 4000:
            raise ValidationFailed("A section body is limited to 4000 characters")
        bad = {m for m in _PLACEHOLDER.findall(s["heading"] + s["body"]) if m not in PLACEHOLDERS}
        if bad:
            raise ValidationFailed(f"Unknown placeholders: {', '.join(sorted(bad))}; allowed: {sorted(PLACEHOLDERS)}")
    lb = content.get("legal_basis")
    if lb is not None and (not isinstance(lb, dict) or set(lb) - {"text", "references"}
                           or not isinstance(lb.get("text"), str) or not lb["text"].strip() or len(lb["text"]) > 4000
                           or not all(isinstance(r, str) for r in lb.get("references", []))):
        raise ValidationFailed("legal_basis must be null or {text, references?} entered by an administrator")
    return {"language": "en", "notes": "", **content, "dataset_types": sorted(set(ds))}


def render(body: str, values: dict) -> str:
    return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")), body)


class TemplateStore:
    def __init__(self, repository, guard, audit):
        self.repository, self.guard, self.audit = repository, guard, audit
        self._seed()

    def _db(self):
        return self.repository.connection

    def _seed(self):
        with self.repository.transaction():
            if self._db().execute("SELECT 1 FROM trinetra_ldra_templates WHERE template_id=?",
                                  (BUILTIN_ID,)).fetchone() is None:
                body = canonical_json(BUILTIN)
                self._db().execute("INSERT INTO trinetra_ldra_templates VALUES (?,?,?,?,?,?)",
                                   (BUILTIN_ID, 1, _now(), "system", body, sha256_text(body)))

    def _admin(self, credential):
        user = self.guard.authenticate(credential)
        try:
            self.guard.policy.administrator(user.user_id)
        except PermissionError:
            self.audit.log_security_violation("LDRA_TEMPLATE_ADMIN_DENIED", user.user_id, {"target_id": "templates"})
            raise AuthorizationDenied("Template administration requires an administrator") from None
        return user

    def _render_row(self, row) -> dict:
        if sha256_text(row["content"]) != row["content_sha256"]:
            from dfap.trinetra.errors import EvidenceIntegrityError
            raise EvidenceIntegrityError()
        reviews = [dict(r) for r in self._db().execute(
            "SELECT * FROM trinetra_ldra_template_reviews WHERE template_id=? AND version=? ORDER BY at, review_id",
            (row["template_id"], row["version"])).fetchall()]
        status = reviews[-1]["decision"] if reviews else "DRAFT_UNREVIEWED"
        return {"template_id": row["template_id"], "version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "content": json.loads(row["content"]),
                "content_sha256": row["content_sha256"], "status": status, "reviews": reviews}

    def get(self, template_id, version=None) -> dict:
        q = "SELECT * FROM trinetra_ldra_templates WHERE template_id=?"
        args = [template_id]
        if version is not None:
            q, args = q + " AND version=?", args + [version]
        with self.repository.lock:
            row = self._db().execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()
            if row is None:
                raise NotFound("Template not found")
            return self._render_row(row)

    def list(self, *, credential) -> list[dict]:
        user = self.guard.authenticate(credential)
        try:
            self.guard.policy.require(user.user_id, "VIEW_REQUEST", active=False)
        except PermissionError:
            raise AuthorizationDenied() from None
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_ldra_templates ORDER BY template_id, version").fetchall()
            return [self._render_row(r) for r in rows]

    def create(self, *, credential, template_id, content) -> dict:
        user = self._admin(credential)
        if not isinstance(template_id, str) or not TEMPLATE_ID.fullmatch(template_id) or template_id == BUILTIN_ID:
            raise ValidationFailed("template_id: 3-64 upper-case letters, digits, '_' or '-'")
        content = validate_content(content)
        with self.repository.transaction():
            latest = self._db().execute("SELECT MAX(version) v FROM trinetra_ldra_templates WHERE template_id=?",
                                        (template_id,)).fetchone()["v"]
            version = (latest or 0) + 1
            body = canonical_json(content)
            self._db().execute("INSERT INTO trinetra_ldra_templates VALUES (?,?,?,?,?,?)",
                               (template_id, version, _now(), user.user_id, body, sha256_text(body)))
        self.audit.log_event("LDRA_TEMPLATE_VERSION_CREATED", "TRINETRALDRATemplate", template_id, user.user_id,
                             {"version": version, "content_sha256": sha256_text(body)})
        return self.get(template_id, version)

    def review(self, *, credential, template_id, version, decision, reference, note="") -> dict:
        user = self.guard.authenticate(credential)
        try:
            self.guard.policy.require(user.user_id, "REVIEW_LEGAL", active=False)
        except PermissionError:
            raise AuthorizationDenied("Template review requires a legal reviewer") from None
        if not (getattr(user, "is_human", False) and getattr(user, "designated_approver", False)):
            raise AuthorizationDenied("Template review requires a designated human legal reviewer")
        if decision not in DECISIONS or not isinstance(reference, str) or not reference.strip():
            raise ValidationFailed(f"decision must be one of {sorted(DECISIONS)} with a review reference")
        current = self.get(template_id, version)
        if current["created_by"] == user.user_id:
            raise AuthorizationDenied("Separation of duties: a template's author cannot review it")
        if decision == "LEGALLY_REVIEWED" and current["template_id"] == BUILTIN_ID:
            raise ValidationFailed("The built-in template has no legal basis and cannot be marked legally reviewed")
        from dfap.trinetra.ldra.model import uid
        review_id = uid("LTR", template_id, version, decision, user.user_id, _now())
        with self.repository.transaction():
            self._db().execute("INSERT INTO trinetra_ldra_template_reviews VALUES (?,?,?,?,?,?,?,?)",
                               (review_id, template_id, version, _now(), user.user_id, decision, reference.strip(),
                                note or ""))
        self.audit.log_event("LDRA_TEMPLATE_REVIEWED", "TRINETRALDRATemplate", template_id, user.user_id,
                             {"version": version, "decision": decision, "reference": reference.strip()})
        return self.get(template_id, version)
