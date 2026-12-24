"""Case-scoped authorization shared by TRINETRA services.

Reuses the LDRM ``AccessPolicy`` (permission + case membership + active case).
Identities, memberships and admission grants come only from host adapters;
request bodies and model output can never construct them.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from dfap.ldrm_subsystem.policy.access_policy import AccessPolicy
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied
from dfap.trinetra.evidence.mappings import canonical_domain

CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
READ, INGEST = "VERIFY_EVIDENCE", "INGEST_DATASET"


class CaseGuard:
    def __init__(self, auth, cases, audit):
        self.auth, self.cases, self.audit = auth, cases, audit
        self.policy = AccessPolicy(auth, cases)

    def require(self, credential: str, case_id: str, permission: str):
        if not isinstance(credential, str) or not credential:
            raise AuthenticationRequired()
        user = self.auth.authenticate(credential)
        if user is None:
            raise AuthenticationRequired()
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
            raise AuthorizationDenied()
        try:
            return self.policy.require(user.user_id, permission, case_id=case_id)
        except PermissionError:
            self.audit.log_security_violation("CASE_ACCESS_DENIED", user.user_id,
                                              {"case_id": case_id, "target_id": case_id,
                                               "permission": permission})
            raise AuthorizationDenied() from None

    def require_principal(self, user_id: str, case_id: str, permission: str):
        """Re-authorize an already-authenticated principal by id (membership may have been revoked)."""
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
            raise AuthorizationDenied()
        try:
            return self.policy.require(user_id, permission, case_id=case_id)
        except PermissionError:
            self.audit.log_security_violation("CASE_ACCESS_DENIED", user_id,
                                              {"case_id": case_id, "target_id": case_id,
                                               "permission": permission})
            raise AuthorizationDenied() from None

    def authenticate(self, credential: str):
        if not isinstance(credential, str) or not credential:
            raise AuthenticationRequired()
        user = self.auth.authenticate(credential)
        if user is None:
            raise AuthenticationRequired()
        return user

    def require_human(self, credential: str, case_id: str, permission: str = READ):
        user = self.require(credential, case_id, permission)
        if not getattr(user, "is_human", False):
            raise AuthorizationDenied("Human reviewer required")
        return user

    def check_grant(self, grant_lookup, grant_id, case_id, source_name, digest, declared_domain):
        """Admission grant must bind the exact bytes, case, filename and interpretation."""
        from dfap.trinetra.ingestion import AdmissionGrant

        grant = grant_lookup(grant_id) if isinstance(grant_id, str) and grant_id else None
        if not isinstance(grant, AdmissionGrant):
            raise AuthorizationDenied("Evidence admission denied")
        granted_domain = "AUTO" if grant.source_domain == "AUTO" else canonical_domain(grant.source_domain)
        requested = canonical_domain(declared_domain) if declared_domain else "AUTO"
        if (grant.grant_id != grant_id or grant.case_id != case_id or grant.source_name != source_name
                or grant.source_sha256 != digest or granted_domain is None or granted_domain != requested
                or grant.evidence_basis not in {"SYNTHETIC", "ANONYMISED", "AUTHORISED"}
                or not grant.authority_reference.strip() or grant.expires_at.tzinfo is None
                or grant.expires_at <= datetime.now(timezone.utc)):
            raise AuthorizationDenied("Evidence admission denied")
        try:
            approver = self.policy.require(grant.approved_by, "AUTHORIZE_REQUEST", case_id=case_id)
        except PermissionError:
            raise AuthorizationDenied("Evidence admission denied") from None
        if not approver.is_human or not approver.designated_approver:
            raise AuthorizationDenied("Human evidence approval required")
        return grant
