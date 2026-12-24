"""Role-based access control: the least-privilege permission matrix (program Module 15, M15.04).

Permissions are what a *role* may do; case assignment decides *where* (the case-level check in
``AccessPolicy.require`` combines both). One matrix serves every TRINETRA service, because every service
authorizes through ``CaseGuard`` -> ``AccessPolicy`` -> the identity adapter's ``verify_permission``.

Design rules:
* investigators handle evidence and draft requests but cannot authorize them;
* supervisors and legal officers are designated approvers (separation of duties is enforced per action);
* auditors read the protected audit trail (metadata, masked) and nothing else - no evidence content;
* administrators manage users, agents and providers and read the audit trail - but do **not** read evidence,
  ingest, approve or sign (an administrator who must also investigate needs a second, investigator account).
"""
from __future__ import annotations

EVIDENCE = {"VERIFY_EVIDENCE", "INGEST_DATASET"}
DRAFTING = {"CREATE_REQUEST", "VIEW_REQUEST", "EDIT_DRAFT", "SUBMIT_REQUEST", "RECEIVE_RESPONSE", "CLOSE_REQUEST",
            "CANCEL_REQUEST"}
APPROVAL = {"VIEW_REQUEST", "REVIEW_LEGAL", "AUTHORIZE_REQUEST", "SIGN_REQUEST"}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "INVESTIGATOR": frozenset(EVIDENCE | DRAFTING),
    "LEGAL_OFFICER": frozenset(APPROVAL),
    "SUPERVISOR": frozenset(EVIDENCE | {"VIEW_REQUEST", "AUTHORIZE_REQUEST", "SIGN_REQUEST", "DISPATCH_REQUEST",
                                        "RECEIVE_RESPONSE", "CLOSE_REQUEST", "CANCEL_REQUEST"}),
    "AUDITOR": frozenset({"SYSTEM_AUDIT"}),
    "ADMIN": frozenset({"MANAGE_PROVIDERS", "MANAGE_USERS", "SYSTEM_AUDIT"}),
}
DESIGNATED_APPROVER_ROLES = frozenset({"LEGAL_OFFICER", "SUPERVISOR"})
ROLES = tuple(ROLE_PERMISSIONS)

# Highly privileged permissions that no role combines (checked by tests).
INCOMPATIBLE = [({"MANAGE_USERS"}, {"VERIFY_EVIDENCE", "AUTHORIZE_REQUEST"}),
                ({"SYSTEM_AUDIT"}, {"INGEST_DATASET", "AUTHORIZE_REQUEST", "EDIT_DRAFT"})]


def permissions_for(role: str) -> frozenset[str]:
    try:
        return ROLE_PERMISSIONS[role]
    except KeyError:
        raise ValueError(f"Unknown role {role}") from None


def matrix() -> list[dict]:
    perms = sorted(set().union(*ROLE_PERMISSIONS.values()))
    return [{"permission": p, **{r: p in ps for r, ps in ROLE_PERMISSIONS.items()}} for p in perms]


__all__ = ["ROLE_PERMISSIONS", "ROLES", "DESIGNATED_APPROVER_ROLES", "permissions_for", "matrix", "INCOMPATIBLE"]
