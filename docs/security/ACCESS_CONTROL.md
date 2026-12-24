# Access control (Module 15, M15.03–M15.05)

## Model

An action is allowed only when all of the following hold:

1. **Authentication** succeeds:
   * a TRINETRA session, through `LocalAuthAdapter`, or
   * a host credential, through the host's `AuthAdapter`.
2. **The role permits it.** Role permissions come from the RBAC matrix (`dfap/trinetra/security/rbac.py`),
   or from the host adapter's permissions.
3. **The user is assigned to the case** (`CaseRegistry` / `CaseAdapter`), and the case is active for writes.
4. **Action-specific rules** pass:
   * the approver is a designated approver and is not the author or creator;
   * a human is required where it matters;
   * consequential assistant actions are confirmed by the proposing user.

Steps 2 and 3 are enforced in one place: `CaseGuard.require(credential, case_id, permission)` →
`AccessPolicy.require` → `auth.verify_permission` and `cases.user_has_case_access`. Every service method
calls the guard first. Agents re-authorize the workflow's principal for their declared permission at
execution time (`guard.require_principal`), so a revoked membership stops queued work.

## RBAC matrix (least privilege)

| Permission | Investigator | Legal officer | Supervisor | Auditor | Administrator |
|---|:-:|:-:|:-:|:-:|:-:|
| VERIFY_EVIDENCE (read evidence, records, analyses, assistant) | ✓ | | ✓ | | |
| INGEST_DATASET (request admission, ingest) | ✓ | | ✓ | | |
| CREATE_REQUEST / EDIT_DRAFT / SUBMIT_REQUEST | ✓ | | | | |
| VIEW_REQUEST | ✓ | ✓ | ✓ | | |
| REVIEW_LEGAL | | ✓ | | | |
| AUTHORIZE_REQUEST / SIGN_REQUEST (designated approver) | | ✓ | ✓ | | |
| DISPATCH_REQUEST | | | ✓ | | |
| RECEIVE_RESPONSE / CLOSE_REQUEST / CANCEL_REQUEST | ✓ | | ✓ | | |
| SYSTEM_AUDIT (audit log, posture, privacy inventory) | | | | ✓ | ✓ |
| MANAGE_USERS (accounts, roles, sessions, MFA reset) | | | | | ✓ |
| MANAGE_PROVIDERS (agents and providers administration) | | | | | ✓ |

Design notes:

* **Administrators do not read evidence, ingest, approve or sign.** An administrator assigned to a case
  is still refused evidence access (tested). An administrator who must also investigate needs a separate
  investigator account.
* **Auditors** read the protected audit trail (metadata, with identifiers masked), the security posture
  and the privacy inventory, and nothing else.
* Combinations that no role may hold are checked by a test: MANAGE_USERS with evidence or approval
  permissions; SYSTEM_AUDIT with ingest, approval or drafting.
* Case managers: supervisors (and administrators) create cases and assign members. Assigning someone
  never grants a permission their role lacks.
* The mock identity adapter (tests and `--demo` only) keeps its historical permissions for backward
  compatibility. It is refused outside demo mode.

## Authentication

Local accounts are managed by `IdentityStore` (`dfap/trinetra/security/identity.py`). Enable them with
`build_services(local_identity=True)` or with the launcher flag `--local-identity`.

| Control | Setting / default |
|---|---|
| Password hashing | scrypt N=2^15, r=8, p=1, 16-byte salt, constant-time compare, rehash on parameter change |
| Password policy | at least `TRINETRA_PASSWORD_MIN_LENGTH` (12) characters; at most 256; not common; must not contain the username; 3 character classes below 20 characters; administrator-set passwords must be changed at first sign-in |
| Sessions | `trn_s_` + 256-bit random token, stored as SHA-256 only; idle timeout `TRINETRA_SESSION_IDLE_MINUTES` (30); absolute lifetime `TRINETRA_SESSION_ABSOLUTE_HOURS` (12) |
| Revocation | logout, password change or reset, role change, disable, MFA enrolment or reset, administrator action |
| MFA | TOTP (RFC 6238, tested against RFC vectors); required for `TRINETRA_MFA_REQUIRED_ROLES` (ADMIN, SUPERVISOR, LEGAL_OFFICER, AUDITOR). These users get a *restricted* session that can only enrol. Secrets are sealed at rest. Replay is refused. |
| Lockout | `TRINETRA_LOGIN_MAX_FAILURES` (5) failures → locked for `TRINETRA_LOGIN_LOCKOUT_MINUTES` (15); an administrator can unlock |
| Throttling | Failed attempts per client hash (20 per 15 min); `TRINETRA_LOGIN_RATE_PER_MINUTE` (10) login requests per client |
| Enumeration | One message for unknown user, wrong password, disabled or locked account; the same scrypt cost for each |
| CSRF | Not applicable: authentication only via the `Authorization` header. Cookies are ignored by the API and dropped by the gateway. |

The administration API needs MANAGE_USERS: `/admin/users`, and `/admin/users/{id}/{role|status|unlock|reset-mfa|password|revoke-sessions}`.
Every action requires a reason and is audited. Administrators cannot change their own role or status,
and the last active administrator cannot be demoted or disabled.

The CLI is `scripts/trinetra_admin.py create-user` (the password is read from the terminal).

## Case-level protection (M15.05)

| Object | Protection |
|---|---|
| Evidence, records, originals | Membership plus VERIFY_EVIDENCE; original and record reads are audited |
| Entities, graph, behaviour, anomalies, timeline | Membership plus VERIFY_EVIDENCE through each service's guard call; graph queries are audited |
| Reports | Membership; a report is addressed only under its own case; redaction floors by role |
| Legal requests | Membership plus VIEW_REQUEST; creation needs CREATE_REQUEST; approval needs a designated approver who is not the author |
| AI assistant | Membership (VERIFY_EVIDENCE or VIEW_REQUEST); index chunks loaded by case and re-validated after search; conversations limited to owner and case; tools re-check permissions |
| Agents | `create_workflow` requires membership and permission; each task re-authorizes the principal for the agent's permission |
| Real-time events | WebSocket and SSE subscriptions need membership plus VERIFY_EVIDENCE; re-checked every few seconds; revocation closes the stream |

Validation (`tests/test_trinetra_security.py`):

* Every one of the **152 case-scoped routes** was called, with every method, by an authenticated
  non-member and by an anonymous caller. The result: no 2xx response and no case data in any body.
* Every one of the **198 non-login API routes** refuses anonymous callers.
* The sweep found one defect, now fixed: a missing-field 500 on `POST …/entity-resolution/review`.
