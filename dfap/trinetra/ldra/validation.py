"""Request validation (program Module 10, M10.06).

Stages: ``draft`` (reported, never blocking), ``submit`` (blocking for UNDER_REVIEW) and ``approve``
(blocking for APPROVED). Target format, dataset compatibility and bounded time windows reuse the LDRM
``ScopeValidator``; TRINETRA adds the evidence, scope, recipient, template and authorization checks.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from dfap.ldrm_subsystem.domain.enums import AuthorityType, DatasetType, TargetType
from dfap.ldrm_subsystem.domain.models import RequestTarget
from dfap.ldrm_subsystem.policy.scope_validator import ScopeValidator
from dfap.trinetra.ldra.analysis import ACTIVE_REQUEST_STATES, parse
from dfap.trinetra.ldra.model import CATEGORIES, LEGAL_REFERENCE

STAGES = ("draft", "submit", "approve")


def _issue(code, severity, field, message, **extra):
    return {"code": code, "severity": severity, "field": field, "message": message, **extra}


def _target(t, dataset):
    try:
        return RequestTarget(target_type=TargetType(t["target_type"]), target_value=t["target_value"],
                             start_time=parse(t["start_time"]), end_time=parse(t["end_time"]),
                             requested_categories=list(t["requested_categories"]),
                             justification=t.get("justification", "")), DatasetType(dataset)
    except (KeyError, ValueError, TypeError, AttributeError):
        return None, None


def validate(content: dict, *, stage: str, index, template: dict | None, parameters: dict,
             authorization: dict | None = None, other_requests=(), request_id=None) -> dict:
    blocking = stage != "draft"
    issues = []
    dataset = content.get("dataset_type")
    for key, minimum in (("purpose", 20), ("justification", 30)):
        if not isinstance(content.get(key), str) or len(content[key].strip()) < minimum:
            issues.append(_issue("MISSING_FIELD", "ERROR", key, f"{key} needs at least {minimum} characters"))
        elif LEGAL_REFERENCE.search(content[key]):
            issues.append(_issue("LEGAL_REFERENCE_IN_FREE_TEXT", "WARNING", key,
                                 "Legal references belong in a legally reviewed template and the approver's "
                                 "authorization fields; TRINETRA does not verify references typed here."))
    if dataset not in CATEGORIES:
        issues.append(_issue("MISSING_FIELD", "ERROR", "dataset_type", f"dataset_type must be one of {sorted(CATEGORIES)}"))
    targets = content.get("targets") or []
    if not 1 <= len(targets) <= 10:
        issues.append(_issue("MISSING_FIELD", "ERROR", "targets", "1 to 10 targets are required"))
    recommended = content.get("recommended_scope") or {}
    for n, t in enumerate(targets):
        field = f"targets[{n}]"
        target, ds = _target(t, dataset) if dataset in CATEGORIES else (None, None)
        if target is None:
            issues.append(_issue("SCOPE_INVALID", "ERROR", field, "Target type, value, times or categories are invalid"))
            continue
        for err in ScopeValidator.validate_target(target, ds):   # LDRM rules reused
            issues.append(_issue("SCOPE_INVALID", "ERROR", field, err))
        cats = t["requested_categories"]
        if any(c.lower() == "all" for c in cats):
            issues.append(_issue("EXCESSIVE_CATEGORIES", "ERROR", field,
                                 "'all' is not a record category; request only the categories needed"))
        unknown = [c for c in cats if c.lower() != "all" and c not in CATEGORIES.get(dataset, {})]
        if unknown:
            issues.append(_issue("UNKNOWN_CATEGORY", "ERROR", field, f"Unknown categories for {dataset}: {unknown}"))
        start, end = target.start_time, target.end_time
        if end > start and end - start > timedelta(days=parameters["max_window_days"]):
            issues.append(_issue("EXCESSIVE_WINDOW", "ERROR" if blocking else "WARNING", field,
                                 f"The window exceeds {parameters['max_window_days']} days"))
        rec = recommended.get(f"{t['target_type']}:{t['target_value']}")
        slack = timedelta(days=parameters["scope_slack_days"])
        if rec and (start < parse(rec["start_time"]) - slack or end > parse(rec["end_time"]) + slack):
            issues.append(_issue("SCOPE_EXCEEDS_SUPPORT", "ERROR" if blocking else "WARNING", field,
                                 f"The period {t['start_time']} to {t['end_time']} is wider than the evidence-supported "
                                 f"period {rec['start_time']} to {rec['end_time']}", supported=rec))
        if len(cats) > (len(rec["requested_categories"]) if rec else 1):
            issues.append(_issue("ADDITIONAL_CATEGORIES", "WARNING", field,
                                 "More categories than the evidence-supported minimum; justify each one"))
        if not index.occurrences(t["target_type"], t["target_value"]):
            issues.append(_issue("UNSUPPORTED_TARGET", "ERROR", field,
                                 "The target identifier does not occur in the case evidence"))
        for other in other_requests:
            if other["request_id"] == request_id or other["status"] not in ACTIVE_REQUEST_STATES:
                continue
            for ot in other["targets"]:
                if (other["dataset_type"] == dataset and ot["target_value"] == t["target_value"]
                        and parse(ot["start_time"]) < end and start < parse(ot["end_time"])):
                    issues.append(_issue("REDUNDANT_WITH_EXISTING_REQUEST", "ERROR" if blocking else "WARNING", field,
                                         f"Request {other['request_number']} ({other['status']}) already covers this "
                                         f"target and period", request_id=other["request_id"]))
    refs = content.get("supporting_evidence") or []
    if not refs:
        issues.append(_issue("NO_SUPPORTING_EVIDENCE", "ERROR", "supporting_evidence",
                             "At least one supporting case record is required"))
    values = {t.get("target_value") for t in targets}
    mentions = False
    for n, r in enumerate(refs):
        record = index.records.get(r.get("record_id")) if isinstance(r, dict) else None
        if record is None or record["evidence_id"] != r.get("evidence_id") or \
                record["provenance"]["row_sha256"] != r.get("row_sha256"):
            issues.append(_issue("INVALID_EVIDENCE_REFERENCE", "ERROR", f"supporting_evidence[{n}]",
                                 "The reference does not match a record of this case (record, evidence and row hash)"))
            continue
        if any(i["value"] in values for i in record.get("identifiers", [])):
            mentions = True
    if refs and not mentions:
        issues.append(_issue("REFERENCES_DO_NOT_MENTION_TARGET", "WARNING", "supporting_evidence",
                             "No supporting record mentions a requested target"))
    recipient = content.get("recipient") or {}
    if stage != "draft" and not (str(recipient.get("name") or "").strip()
                                 and (str(recipient.get("provider_id") or "").strip()
                                      or str(recipient.get("address") or "").strip())):
        issues.append(_issue("MISSING_RECIPIENT", "ERROR", "recipient",
                             "Recipient name and a provider id or address are required (entered by a person)"))
    if template is None:
        issues.append(_issue("TEMPLATE_NOT_FOUND", "ERROR", "template", "The template version does not exist"))
    else:
        if dataset not in template["content"]["dataset_types"]:
            issues.append(_issue("TEMPLATE_DATASET_MISMATCH", "ERROR", "template",
                                 f"Template does not cover dataset {dataset}"))
        if template["status"] == "RETIRED":
            issues.append(_issue("TEMPLATE_RETIRED", "ERROR", "template", "The template version is retired"))
        elif template["status"] != "LEGALLY_REVIEWED":
            issues.append(_issue("TEMPLATE_NOT_LEGALLY_REVIEWED", "ERROR" if stage == "approve" else "WARNING",
                                 "template", "Approval requires a legally reviewed template version"))
        elif not template["content"].get("legal_basis"):
            issues.append(_issue("LEGAL_BASIS_MISSING", "ERROR" if stage == "approve" else "WARNING", "template",
                                 "The template has no legal basis text; TRINETRA does not supply one"))
    if stage == "approve":
        a = authorization or {}
        missing = [k for k in ("authority_type", "authority_reference", "issuing_authority")
                   if not str(a.get(k) or "").strip()]
        if missing:
            issues.append(_issue("MISSING_AUTHORIZATION", "ERROR", "authorization",
                                 f"Required authorization fields: {', '.join(missing)}"))
        elif a["authority_type"] not in AuthorityType.__members__:
            issues.append(_issue("MISSING_AUTHORIZATION", "ERROR", "authorization.authority_type",
                                 f"authority_type must be one of {sorted(AuthorityType.__members__)}"))
        if a.get("valid_until"):
            try:
                until = datetime.fromisoformat(str(a["valid_until"]).replace("Z", "+00:00"))
                if until.tzinfo is None or until <= datetime.now(timezone.utc):
                    raise ValueError
            except ValueError:
                issues.append(_issue("AUTHORIZATION_EXPIRED", "ERROR", "authorization.valid_until",
                                     "valid_until must be a future time with a time zone"))
    valid = not any(i["severity"] == "ERROR" for i in issues)
    return {"stage": stage, "valid": valid, "errors": sum(i["severity"] == "ERROR" for i in issues),
            "warnings": sum(i["severity"] == "WARNING" for i in issues), "issues": issues}
