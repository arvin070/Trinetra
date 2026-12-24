"""Report templates (program Module 12, M12.07).

A template chooses the report type (EXECUTIVE or TECHNICAL), which sections appear and in what order, how
many statements a section lists, whether figures and the citation appendix are included, and the minimum
redaction for exports made from it. Templates are versioned and immutable: changing one creates a new
version (the full history is kept); retiring one is a new version with ``retired: true``. Administrators
manage templates; every report records the exact template id, version and content hash it used.

A template cannot remove the evidence integrity, gaps-and-limitations or references sections, and cannot
hide hypotheses or conflicts: it may only shorten lists (the full lists stay in the JSON export).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from dfap.trinetra.errors import AuthorizationDenied, EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.reporting.model import REPORT_TYPES, SECTIONS
from dfap.trinetra.reporting.redaction import POLICIES

TEMPLATE_ID = re.compile(r"[A-Z0-9][A-Z0-9_-]{2,63}\Z")
REQUIRED_SECTIONS = {"case_information", "integrity", "gaps_limitations", "references"}
OPTIONS = {"max_statements_per_section": (int, 1, 5000), "include_figures": (bool,), "include_citation_appendix": (bool,),
           "minimum_redaction": (str,), "summary_sentences": (int, 1, 12)}

BUILTINS = {
    "TECHNICAL-DETAILED": {
        "title": "Detailed technical forensic report", "report_type": "TECHNICAL", "sections": list(SECTIONS),
        "options": {"max_statements_per_section": 400, "include_figures": True, "include_citation_appendix": True,
                    "minimum_redaction": "NONE", "summary_sentences": 10},
        "notes": "Built-in. Every section, all figures and the full citation appendix."},
    "EXECUTIVE-SUMMARY": {
        "title": "Executive forensic report", "report_type": "EXECUTIVE",
        "sections": ["case_information", "objectives", "executive_summary", "evidence_inventory", "integrity",
                     "relationships", "timeline", "anomalies", "ldra", "gaps_limitations",
                     "investigator_observations", "references"],
        "options": {"max_statements_per_section": 8, "include_figures": True, "include_citation_appendix": False,
                    "minimum_redaction": "PARTIAL", "summary_sentences": 6},
        "notes": "Built-in. Key statements per section with their citation ids; the citation table lists only "
                 "the citations used. Exports are at least PARTIAL-redacted."},
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def validate(content) -> dict:
    if not isinstance(content, dict):
        raise ValidationFailed("Template content must be an object")
    unknown = set(content) - {"title", "report_type", "sections", "options", "notes", "retired"}
    if unknown:
        raise ValidationFailed(f"Unknown template fields: {', '.join(sorted(unknown))}")
    if not isinstance(content.get("title"), str) or not 3 <= len(content["title"].strip()) <= 200:
        raise ValidationFailed("title is required (3-200 characters)")
    if content.get("report_type") not in REPORT_TYPES:
        raise ValidationFailed(f"report_type must be one of {list(REPORT_TYPES)}")
    sections = content.get("sections")
    if not isinstance(sections, list) or not sections or len(set(sections)) != len(sections) \
            or not set(sections) <= set(SECTIONS):
        raise ValidationFailed(f"sections must be distinct section ids from {list(SECTIONS)}")
    missing = REQUIRED_SECTIONS - set(sections)
    if missing:
        raise ValidationFailed(f"A report must include the sections {sorted(missing)}")
    options = content.get("options") or {}
    if not isinstance(options, dict) or set(options) - set(OPTIONS):
        raise ValidationFailed(f"options may contain {sorted(OPTIONS)}")
    for k, v in options.items():
        spec = OPTIONS[k]
        if not isinstance(v, spec[0]) or (spec[0] is int and (isinstance(v, bool) or not spec[1] <= v <= spec[2])):
            raise ValidationFailed(f"option {k} is invalid")
    if options.get("minimum_redaction", "NONE") not in POLICIES:
        raise ValidationFailed(f"minimum_redaction must be one of {list(POLICIES)}")
    if "notes" in content and (not isinstance(content["notes"], str) or len(content["notes"]) > 2000):
        raise ValidationFailed("notes: up to 2000 characters")
    base = BUILTINS["TECHNICAL-DETAILED"]["options"]
    return {"notes": "", "retired": bool(content.get("retired", False)), **content,
            "title": content["title"].strip(), "options": {**base, **options}}


class ReportTemplateStore:
    def __init__(self, repository, guard, audit):
        self.repository, self.guard, self.audit = repository, guard, audit
        self._seed()

    def _db(self):
        return self.repository.connection

    def _seed(self):
        with self.repository.transaction():
            for tid, content in BUILTINS.items():
                if self._db().execute("SELECT 1 FROM trinetra_report_templates WHERE template_id=?",
                                      (tid,)).fetchone() is None:
                    body = canonical_json(validate(content))
                    self._db().execute("INSERT INTO trinetra_report_templates VALUES (?,?,?,?,?,?)",
                                       (tid, 1, _now(), "system", body, sha256_text(body)))

    def _render(self, row) -> dict:
        if sha256_text(row["content"]) != row["content_sha256"]:
            raise EvidenceIntegrityError()
        return {"template_id": row["template_id"], "version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "content": json.loads(row["content"]),
                "content_sha256": row["content_sha256"]}

    def get(self, template_id, version=None) -> dict:
        q, args = "SELECT * FROM trinetra_report_templates WHERE template_id=?", [template_id]
        if version is not None:
            q, args = q + " AND version=?", args + [version]
        with self.repository.lock:
            row = self._db().execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()
        if row is None:
            raise NotFound("Report template not found")
        return self._render(row)

    def usable(self, template_id, version=None) -> dict:
        t = self.get(template_id, version)
        if t["content"]["retired"]:
            raise ValidationFailed("This template version is retired")
        return t

    def _member(self, credential):
        user = self.guard.authenticate(credential)
        try:
            self.guard.policy.require(user.user_id, "VIEW_REQUEST", active=False)
        except PermissionError:
            raise AuthorizationDenied() from None
        return user

    def list(self, *, credential) -> list[dict]:
        self._member(credential)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_report_templates ORDER BY template_id, version").fetchall()
        return [self._render(r) for r in rows]

    def history(self, *, credential, template_id) -> list[dict]:
        self._member(credential)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_report_templates WHERE template_id=? ORDER BY version",
                                      (template_id,)).fetchall()
        if not rows:
            raise NotFound("Report template not found")
        return [self._render(r) for r in rows]

    def save(self, *, credential, template_id, content) -> dict:
        """Create a template or add a version to it (administrators only)."""
        user = self.guard.authenticate(credential)
        try:
            self.guard.policy.administrator(user.user_id)
        except PermissionError:
            self.audit.log_security_violation("REPORT_TEMPLATE_ADMIN_DENIED", user.user_id, {"target_id": "templates"})
            raise AuthorizationDenied("Report template administration requires an administrator") from None
        if not isinstance(template_id, str) or not TEMPLATE_ID.fullmatch(template_id):
            raise ValidationFailed("template_id: 3-64 upper-case letters, digits, '_' or '-'")
        content = validate(content)
        body = canonical_json(content)
        with self.repository.transaction():
            latest = self._db().execute("SELECT MAX(version) v FROM trinetra_report_templates WHERE template_id=?",
                                        (template_id,)).fetchone()["v"]
            version = (latest or 0) + 1
            self._db().execute("INSERT INTO trinetra_report_templates VALUES (?,?,?,?,?,?)",
                               (template_id, version, _now(), user.user_id, body, sha256_text(body)))
        self.audit.log_event("REPORT_TEMPLATE_VERSION_CREATED", "TRINETRAReportTemplate", template_id, user.user_id,
                             {"version": version, "content_sha256": sha256_text(body),
                              "retired": content["retired"]})
        return self.get(template_id, version)
